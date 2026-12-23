# Security policy

## Reporting a problem

Please do not open a public issue. Use GitHub's private form instead:
[report a vulnerability](https://github.com/texoflow/texoflow/security/advisories/new).

Useful to know: the version (`texo --version`), your operating system, what you did, and what an attacker
could gain. A small workflow that shows the problem helps most. Please leave out real keys and private data.

You should hear back within seven days. We will tell you whether we can confirm the problem and what we
plan to do, and agree with you on when to publish it. If you want, you are named in the notes.

## Versions

Texo Flow is before 1.0, so only the newest release gets fixes.

## What counts

[The security page](guide/security.md) says what Texo Flow promises and what it does not. Getting past
one of these is a security problem:

- permissions for hosts, files and secrets, and the addresses and files that are always blocked
- the check for untrusted text, private data and a way out in one path
- approvals: approving something other than what was shown
- secrets: a value in a file, log, result or message, or sent to a host it was not stored for
- the Studio: another website or another computer reaching it
- running code from a workflow, agent, test or settings file

A model that gives a wrong answer, or follows bad instructions without getting past a permission, is not.
Neither is a Python tool that does something its author wrote.
