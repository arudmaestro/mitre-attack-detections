# MITRE ATT&CK Detection Library

[![CI](https://github.com/arudmaestro/mitre-attack-detections/actions/workflows/ci.yml/badge.svg)](https://github.com/arudmaestro/mitre-attack-detections/actions/workflows/ci.yml) [![License: DRL 1.1](https://img.shields.io/badge/license-DRL%201.1-blue)](LICENSE)

Community detection content for every MITRE ATT&CK technique and sub-technique, written for:

- **Sigma** (vendor-neutral source of truth)
- **Splunk Enterprise Security** (SPL)
- **Microsoft Sentinel** (KQL)

## Coverage

All 706 techniques and sub-techniques of ATT&CK Enterprise v20.1 are covered: 320 with detection rules and 386 with documented guidance where no reliable log-based rule exists.

**[Open the coverage map in ATT&CK Navigator](https://mitre-attack.github.io/attack-navigator/#layerURL=https%3A%2F%2Fraw.githubusercontent.com%2Farudmaestro%2Fmitre-attack-detections%2Fmain%2Fcoverage%2Fattack-coverage-all.json)** - green: detection rules, yellow: guidance only. Right-click a technique to open its README or detection guide.

Per-platform layers (Windows, Linux, macOS, cloud), coverage by tactic and the colour legend are in [coverage/README.md](coverage/README.md).

## Import packages

- **Splunk Enterprise Security** - an app with 721 correlation searches, index names set once through macros. Download the `.tgz` from [Releases](https://github.com/arudmaestro/mitre-attack-detections/releases/latest).
- **Microsoft Sentinel** - ARM templates with 684 scheduled analytics rules, one per data source, with Deploy to Azure buttons.

Every rule is installed disabled. Setup, index macros, tuning and deployment: [packages/README.md](packages/README.md).

## Layout

```
detections/<TechniqueID>/                  # technique-level content
detections/<TechniqueID>/<SubTechID>/      # sub-technique content
    README.md     # what the technique is, how the detections work, FPs, tuning
    <ID>_detection_guide.pdf  # detection guide: rules, validation, tuning, hunting
    sigma/        # *.yml Sigma rules
    splunk/       # *.spl Splunk ES searches (raw + CIM)
    sentinel/     # *.kql Sentinel queries (MDE + SecurityEvent)
    tests/        # Atomic Red Team emulation commands and .ps1/.sh scripts
templates/        # starting points for new rules and READMEs
docs/             # conventions and contribution guidance
coverage/         # ATT&CK Navigator coverage layers (generated)
packages/         # Splunk app and Sentinel ARM templates (generated)
```

Only create folders for the platforms you actually have content for. Techniques with no reliable log-based detection have only a README marked "guidance only".

Progress is tracked in `MITRE_ATTACK_Detection_Tracker.xlsx`; see also [docs/roadmap.md](docs/roadmap.md).

## Quick start

1. Copy the files in `templates/` into `detections/<TechniqueID>/[<SubTechID>/]`.
2. Write the Sigma rule first, then port it to SPL and KQL.
3. Document tests and tuning notes in the technique `README.md`.

See [docs/conventions.md](docs/conventions.md) and [CONTRIBUTING.md](CONTRIBUTING.md).

## Continuous integration

Every push and pull request runs [CI](.github/workflows/ci.yml):

- **Rules and structure** - YAML lint, `sigma check`, ATT&CK v20.1 tags (technique matches the folder, tactics are valid), every Sigma rule has its Splunk and Sentinel queries, every ATT&CK technique has a README, detections have tests, README links resolve, the coverage layers in `coverage/` match the repository content.
- **Import packages** - the Splunk app and Sentinel templates in `packages/` match the query files, the app passes Splunk AppInspect, and every Sentinel rule validates against Microsoft's ARM schema.
- **Shell tests** - `bash -n` and ShellCheck for `tests/*.sh`.
- **PowerShell tests** - parser check and PSScriptAnalyzer (errors) for `tests/*.ps1`.

CI checks consistency and syntax; it does not run queries against data. Test every rule in your own Splunk / Sentinel before enabling it.

## License

Detection rules and queries are released under the [Detection Rule License (DRL) 1.1](LICENSE). When you share or use the rules, keep the author attribution and a link to this repository.

