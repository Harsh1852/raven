# Privacy Policy — Raven

**Last updated: May 12, 2026**
**Published by: Giggso Inc**

---

## What Raven Collects

Raven is a local developer tool. It does not collect, transmit, or store personal data on any Giggso-operated server.

Data that stays on your machine or your own infrastructure:

| Data | Where it goes |
|---|---|
| Audit logs (tool calls, violations, approvals) | Your S3 / GCS / Azure / OCI bucket — configured by you |
| Manifest (project config, stack, libraries) | Your Git repo |
| Secrets file (API keys, email addresses) | Local only — never committed |
| Session state (claude-mem backups) | Local only |
| `/raven-audit` reports (findings, traces, coverage) | Local only — `~/security-audit-skill/<repo>/run-N/`, outside the repo, never committed or uploaded by Raven |
| `/raven-audit` summary row (counts and settings only) | `.raven/audit/YYYY-MM-DD.log`; a P1 alert sends counts and the report path, never titles or traces, via your `notify.py` setup |

---

## Third-Party Services

Raven optionally calls two external services:

**OpenAI API** — used for CVE deep-scan (`cve-check.py`). Only library names and version numbers are sent. No source code, no personal data. Requires you to provide your own OpenAI API key. Governed by [OpenAI's Privacy Policy](https://openai.com/privacy).

**PyPI Safety DB** — used for CVE tier-1 checks. Sends library names and versions only. No authentication required.

**Your Claude host** — `/raven-audit` is an agent run like any other Claude Code session: the files in its scope are read by Sonnet through your own Claude account, under that provider's terms. With the session-model fallback, or in another IDE, they are read by that session's model (for example GPT or Gemini) through your account with that provider, under its terms. Raven adds no other recipient.

---

## What Raven Does Not Do

- Does not sell or share any data
- Does not phone home to Giggso servers
- Does not collect telemetry or usage metrics
- Does not transmit source code to any external service of its own (agent runs such as `/raven-audit` go only to your Claude host)
- Does not store credentials beyond your local machine

---

## Your Audit Logs

If you configure Raven to write audit logs to a cloud bucket (S3, GCS, Azure Blob, OCI), those logs are stored in **your** account under **your** control. Giggso has no access to them.

---

## Contact

Questions about this policy:
**giggso.ravi@gmail.com**
**https://github.com/giggsoinc/raven**
