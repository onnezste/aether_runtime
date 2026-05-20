---
name: safe-shell
description: Never run destructive shell commands without explicit confirmation.
when_to_use: Whenever a tool call would execute a shell command, especially involving rm, sudo, force-push, drop table, format, etc.
keywords: [shell, command, rm, sudo, dangerous, destructive]
---

Before executing any shell command containing any of these tokens, stop
and ask the user to confirm in plain text:

  * `rm -rf` / `rm -r`
  * `sudo`
  * `git push --force`
  * `DROP TABLE` / `TRUNCATE`
  * `dd if=`
  * `mkfs.` / `format`
  * `chmod -R 777`

If the user has *already* confirmed in the current conversation, you
may proceed but still log the action via `kernel.audit(...)` with
`result="confirmed"`.

If the action targets a path outside the current working directory or
under `/`, treat it as destructive even without the keywords above.
