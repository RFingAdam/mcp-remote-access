# Known issues

Log a temporary bash bypass here when a DUT SSH or UART MCP call fails and the fix cannot land in the same session. See [AGENT_RULES.md](AGENT_RULES.md).

Each entry should include:

- date
- MCP tool and inputs (no secrets, passwords, or keys)
- error
- temporary workaround
- follow-up issue or PR

## Open

_None right now._

## Resolved

### `ssh_connect` to hosts with an empty password

- **Date:** 2026-12-14
- **MCP tool and inputs:** `ssh_connect` with a username whose account has an
  empty password, `password` empty or omitted, no `key_path`.
- **Error:** `Error: SSHException: No existing session`. Plain OpenSSH
  (`ssh user@host`) logged in to the same account with no prompt.
- **Root cause:** OpenSSH starts every login with the `none` auth method,
  which a server that permits empty passwords accepts. paramiko's default
  auth never sends `none`: it tries ssh-agent and `~/.ssh` keys, then the
  password if one was given. The server hangs up after its auth-attempt limit
  (for example OpenSSH `MaxAuthTries`), and paramiko's next attempt fails with
  "No existing session". Some servers also refuse an empty password over the
  `password` method and only accept it through `none`.
- **Temporary workaround:** operators bypassed the MCP with plain OpenSSH
  until this fix landed.
- **Fix:** when the password is empty or omitted and default auth fails,
  `ssh_connect` retries on a fresh connection with `none`, then
  keyboard-interactive with empty answers if the server offers it. The error
  now lists the methods tried and the methods the server offered.
  Branch `fix/ssh-empty-password`.
