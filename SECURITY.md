# Security policy

Ashnazg is an experimental tool that can control Android devices and start
local runtime processes. Treat tokens, device data, app data, screenshots,
logs, and runtime artifacts as sensitive.

## Report a vulnerability privately

Use GitHub's private vulnerability report for this repository.

[Report a vulnerability privately](https://github.com/edufelip/ashnazg/security/advisories/new)

Do not put vulnerability details in a public issue, pull request, discussion,
commit message, or attachment. The private advisory is the supported reporting
channel and keeps the initial conversation restricted to the repository's
security maintainers.

If GitHub cannot open the private report form, do not disclose the details in a
public issue. Use a blank issue only to say `Private security contact needed`
and ask for a private reporting channel. Do not include the affected code,
exploit steps, credentials, logs, screenshots, or identifying data. Wait for
maintainers to provide or restore a private route.

## Include in a report

Please provide the following inside the private report.

- the affected release, commit, or package and the component or command.
- a short impact statement and the conditions needed to trigger it.
- minimal reproduction steps using synthetic data, where possible.
- host OS/architecture and Android API or iOS runtime details, without device
  serials, usernames, home paths, IP addresses, or private application names.
- redacted logs or a minimal patch if they are needed to understand the issue.
- whether the report is already known to affect a public release.

Replace secrets with `<redacted>`. Never include access tokens, passwords,
private keys, customer or personal data, private URLs, unredacted screenshots,
APK/device dumps, or production credentials. If a maintainer needs a sensitive
artifact, arrange the transfer within the private advisory conversation.

Maintainers will triage reports privately and coordinate any fix or disclosure
with the reporter. This project does not promise a response or remediation
time. Please do not test a suspected issue against devices or accounts that you
do not own or have explicit permission to use.
