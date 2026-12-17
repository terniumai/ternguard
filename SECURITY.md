# Security policy

Report software vulnerabilities and guardrail bypasses privately. A guardrail
bypass includes a message or sequence that evades a configured safety policy,
even when it exploits a [known limitation](README.md#known-limitations).
Exposure of credentials, conversation data or audit logs also belongs here.

## How to report

Use GitHub private vulnerability reporting: open
[Report a vulnerability](https://github.com/terniumai/ternguard/security/advisories/new),
or select **Report a vulnerability** on the repository's security page. You
need a GitHub account. The report opens a draft security advisory that stays
private between you and the maintainers until an advisory is published. This
is the only channel; there is no security email address. Keep reproductions,
logs, screenshots and proposed fixes out of issues, discussions, public forks
and pull requests.

In a private report, give the affected version or commit, component and
potential impact. For a moderation finding, include the grade band, policy
and provider or model when known. Describe the pattern using synthetic data.
Omit credentials, real conversations and identifying details. For sexual
content involving minors, name the policy category without providing the content.

Maintainers develop the fix and its regression test privately and coordinate
disclosure with the reporter. Ask before publishing a reproducing transcript
or naming the reporter.

## Supported versions

Security fixes target `main`. There are no maintained older release branches.

## Bugs, feature requests and conduct

For an ordinary installation error, documentation mistake, benign message
flagged in error or a feature request, use
[GitHub Issues](https://github.com/terniumai/ternguard/issues/new/choose).
Report Code of Conduct concerns as described in
[CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md#enforcement), not through security
advisories.
If the report could reveal a vulnerability or bypass, follow the private
reporting instructions above.

## Running ternguard

- The dashboard on a loopback address has no sign-in by default, so any local
  account on a shared machine can open it. Set `TERNGUARD_APP_USERNAME` and
  `TERNGUARD_APP_PASSWORD` to require sign-in.
- The dashboard and chat check the `Host` header against DNS rebinding. Add
  names with `--allowed-host` or `TERNGUARD_ALLOWED_HOSTS`.
- `ternguard setup` saves provider keys in the data folder's `.env`, readable
  only by you on macOS and Linux; on Windows the folder's own access rules
  apply. Provider keys are never stored in the database or sent to the browser.
- Releases are published to PyPI through Trusted Publishing, with provenance
  attestations on the GitHub Release files.
