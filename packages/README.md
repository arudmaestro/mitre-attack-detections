# Import packages

Ready-to-import versions of the detection queries in this repository:

| Package | Contents | Get it |
|---|---|---|
| Splunk app `mitre_attack_detections` | 721 Splunk Enterprise Security correlation searches | `.tgz` on the [Releases page](https://github.com/arudmaestro/mitre-attack-detections/releases/latest) |
| Microsoft Sentinel ARM templates | 684 scheduled analytics rules in 3 templates | Deploy to Azure buttons below, or `.json` on the Releases page |

**Every rule is installed disabled.** Test each rule over your own historical data, tune it, then enable it. The rules are `experimental` (see each technique's README and detection guide).

The packages are generated from the `.spl` and `.kql` files by [build_packages.py](../.github/ci/build_packages.py). Do not edit `packages/splunk` or `packages/sentinel` by hand. CI fails if they don't match the query files.

## Splunk Enterprise Security

### Install

1. Download `mitre_attack_detections-<version>.tgz` from the [latest release](https://github.com/arudmaestro/mitre-attack-detections/releases/latest).
2. Install it on the search head where Enterprise Security runs: **Apps > Manage Apps > Install app from file**. On Splunk Cloud, upload it as a private app. The package passes Splunk AppInspect, including the Splunk Cloud checks, in CI.
3. The searches show up in **Enterprise Security > Content Management** as correlation searches named `MITRE ATT&CK - <technique> - <title>`. Each one creates a notable event with its severity and an ATT&CK annotation.

### Point the searches at your indexes

The searches don't hardcode index names. They use these macros:

| Macro | Default definition | Used by |
|---|---|---|
| `attack_sysmon` | `source="XmlWinEventLog:Microsoft-Windows-Sysmon/Operational"` | 271 searches (Splunk Add-on for Sysmon) |
| `attack_wineventlog_security` | `source IN ("XmlWinEventLog:Security", "WinEventLog:Security")` | 17 searches (Splunk Add-on for Microsoft Windows) |
| `attack_aws_cloudtrail` | `sourcetype="aws:cloudtrail"` | 17 searches (Splunk Add-on for AWS) |
| `attack_summariesonly` | `summariesonly=false allow_old_summaries=true fillnull_value="null"` | 416 CIM searches (`tstats` on the Endpoint data model) |

The defaults contain no index. If the roles that run the searches don't search your Sysmon / Security / CloudTrail indexes by default, redefine the macros. Do this in **Settings > Advanced search > Search macros**, or in `local/macros.conf` of the app:

```ini
[attack_sysmon]
definition = index=edr_win source="XmlWinEventLog:Microsoft-Windows-Sysmon/Operational"

[attack_wineventlog_security]
definition = index=wineventlog source IN ("XmlWinEventLog:Security", "WinEventLog:Security")
```

The CIM searches need no index. The CIM add-on's data model settings decide which indexes feed the Endpoint data model. Once the data model is accelerated, set `attack_summariesonly` to `summariesonly=true allow_old_summaries=true fillnull_value="null"` for much faster searches.

Changes in `local/` are kept when you upgrade the app.

### Raw or CIM version

Most Windows techniques have two searches: a raw Sysmon search (`(raw Sysmon events)`) and a CIM search (`(CIM Endpoint.Processes)` / `(CIM Endpoint.Registry)`). Linux and macOS searches are CIM only. Enable the version that matches your data, not both.

### Tuning

Every search ends with its own filter macro, named after the query file, for example `proc_creation_win_powershell_encoded_command_filter`. The default is `search *`. Redefine it to exclude known false positives without editing the search:

```ini
[proc_creation_win_powershell_encoded_command_filter]
definition = search NOT (ParentImage="*\\ccmexec.exe" OR User="CONTOSO\\svc_deploy")
```

Notables are throttled for 1 hour on the search's output fields (for example host, user and command line), so a repeating event doesn't open a new notable every 15 minutes.

### Schedule

Searches run every 15 minutes over `-20m@m` to `-5m@m`, which leaves 5 minutes for indexing delay. The password-spray search uses 1-hour buckets, so it runs hourly over the last complete hour.

## Microsoft Sentinel

### Deploy

Pick the templates for the data you have. A rule whose table isn't in the workspace fails to deploy.

| Template | Rules | Needs | Deploy |
|---|---:|---|---|
| [defender_for_endpoint.json](sentinel/defender_for_endpoint.json) | 423 | `DeviceProcessEvents`, `DeviceRegistryEvents`, `DeviceNetworkEvents` (Microsoft Defender XDR connector) | [![Deploy to Azure](https://aka.ms/deploytoazurebutton)](https://portal.azure.com/#create/Microsoft.Template/uri/https%3A%2F%2Fraw.githubusercontent.com%2Farudmaestro%2Fmitre-attack-detections%2Fmain%2Fpackages%2Fsentinel%2Fdefender_for_endpoint.json) |
| [windows_security_events.json](sentinel/windows_security_events.json) | 244 | `SecurityEvent` (Windows Security Events via AMA connector) | [![Deploy to Azure](https://aka.ms/deploytoazurebutton)](https://portal.azure.com/#create/Microsoft.Template/uri/https%3A%2F%2Fraw.githubusercontent.com%2Farudmaestro%2Fmitre-attack-detections%2Fmain%2Fpackages%2Fsentinel%2Fwindows_security_events.json) |
| [aws_cloudtrail.json](sentinel/aws_cloudtrail.json) | 17 | `AWSCloudTrail` (Amazon Web Services connector) | [![Deploy to Azure](https://aka.ms/deploytoazurebutton)](https://portal.azure.com/#create/Microsoft.Template/uri/https%3A%2F%2Fraw.githubusercontent.com%2Farudmaestro%2Fmitre-attack-detections%2Fmain%2Fpackages%2Fsentinel%2Faws_cloudtrail.json) |

Choose the resource group of the Log Analytics workspace and enter the workspace name. Keep **Rules Enabled** = `false`. You need the **Microsoft Sentinel Contributor** role on the workspace.

With the Azure CLI:

```bash
az deployment group create --resource-group <workspace-resource-group> --template-uri https://raw.githubusercontent.com/arudmaestro/mitre-attack-detections/main/packages/sentinel/defender_for_endpoint.json --parameters workspace=<workspace-name>
```

The rules appear under **Analytics > Active rules**, disabled. Rule IDs are fixed, so redeploying a newer version updates the existing rules instead of creating duplicates. Redeploying also overwrites changes made to those rules in the portal, so keep your tuning in a copy of the rule or reapply it after an update.

### What the rules do

- **Schedule:** every 15 minutes, looking back 30 minutes. An alert fires when the query returns any results. The password-spray rule (1-hour buckets) runs hourly over 2 hours.
- **Incidents:** each run creates one alert, and alerts for the same entities within 5 hours are grouped into one incident. The overlapping lookback therefore doesn't open duplicate incidents.
- **Entities:** host, account, process, IP and registry entities are mapped from the query output.
- **ATT&CK mapping:** each rule has its technique and sub-technique.
  - Sentinel doesn't yet accept the ATT&CK v19+ tactics *Stealth* and *Defense Impairment*, so rules in those tactics are tagged **DefenseEvasion**.
  - Sub-techniques need a preview API version, so the templates use `2025-04-01-preview`.
- **Duplicate titles:** where a technique has both a Defender and a SecurityEvent rule with the same title, the SecurityEvent one has ` (SecurityEvent)` added to its name.

### Known limitation

71 rules map to techniques added after ATT&CK v16, for example T1685 and T1686. Sentinel documents ATT&CK v16 support. Microsoft's ARM schema accepts these IDs, but this hasn't been confirmed against a live workspace. If a deployment rejects a technique ID, please [open an issue](https://github.com/arudmaestro/mitre-attack-detections/issues) with the error message.

## Releases

Maintainers: set the version in `packages/VERSION`, regenerate (`python .github/ci/build_packages.py .`), commit, then push a matching tag (`git tag v1.0.0 && git push origin v1.0.0`). The [Release workflow](../.github/workflows/release.yml) builds the Splunk app, runs AppInspect and the Sentinel schema checks, and publishes the files with `SHA256SUMS.txt`.
