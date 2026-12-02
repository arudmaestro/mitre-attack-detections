MITRE ATT&CK Detections for Splunk Enterprise Security - version 1.0.0
https://github.com/arudmaestro/mitre-attack-detections

This app adds 721 Splunk Enterprise Security correlation searches mapped to MITRE ATT&CK
Enterprise techniques. Every search is installed DISABLED. Nothing runs until you enable it.

Requirements
  - Splunk Enterprise Security (the searches create notable events and use ATT&CK annotations).
  - Data for the searches you enable:
      Sysmon (Splunk Add-on for Sysmon)                       macro attack_sysmon
      Windows Security log (Splunk Add-on for Microsoft Windows) macro attack_wineventlog_security
      AWS CloudTrail (Splunk Add-on for AWS)                   macro attack_aws_cloudtrail
      CIM Endpoint data model (Processes, Registry)            searches named "(CIM Endpoint...)"

Setup
  1. Install the app on the search head where Enterprise Security runs.
  2. Point the macros at your indexes. Create local/macros.conf in this app, or use
     Settings > Advanced search > Search macros. Example:
         [attack_sysmon]
         definition = index=edr_win source="XmlWinEventLog:Microsoft-Windows-Sysmon/Operational"
     Without an index, the searches use the indexes searched by default for the role that runs them.
  3. Once the Endpoint data model is accelerated, redefine attack_summariesonly with summariesonly=true.
  4. Each search has a tuning macro named <search file name>_filter (default: search *).
     Redefine it to exclude known false positives, e.g.  search NOT user="svc_deploy".
  5. Test each search over historical data, tune it, then enable it in
     Enterprise Security > Content Management (or Settings > Searches, reports, and alerts).

Most techniques have two versions of a search: a raw-event search (Sysmon / Windows Security) and a
CIM search. Enable the one that matches your data, not both.

Your changes go in local/ and are kept when the app is upgraded.

License: Detection Rule License (DRL) 1.1 - see LICENSE.txt.
