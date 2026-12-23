# codex-profile-wrapper

Choose a profile when you run `codex`. Pick up an old session with the right provider using `codex resume`.

![Profile picker with default, local, review and team profiles](docs/profiles.svg)

## Install

From the checkout, on macOS or Linux with [Codex CLI](https://developers.openai.com/codex/cli/) and Python 3.11+ installed, run

```sh
./install.sh
codex
```

The installer uses only the Python standard library. It links `~/.local/bin/codex` to the wrapper and keeps the original executable in place. If it prints an `export PATH` line, add it to your shell config and reopen the terminal.

- To specify the original CLI, use `./install.sh --codex /path/to/codex`.
- If a regular file already occupies that entry, use `./install.sh --bin-dir ~/.local/codex-wrapper-bin`.

## Add a profile

**default** uses your base Codex settings. The menu discovers `*.config.toml` files in `$CODEX_HOME` (usually `~/.codex`) on every launch. For example, save this in `~/.codex/review.config.toml` and run `codex` again.

```toml
model_reasoning_effort = "high"
```

Type to search. Use **↑ / ↓** and **Enter**, or press **1–9** to pick a profile directly. **Esc** clears the search or cancels.

## Resume a session

![Session picker showing each session's profile and colored title](docs/sessions.svg)

| Command | Action |
| --- | --- |
| `codex resume` | Browse this directory's sessions |
| `codex resume --all` | Search across directories |
| `codex resume --last` | Continue the latest session here |
| `codex resume <id>` | Open a specific session |

The wrapper reads the provider ID from Codex's local SQLite index. A unique match opens automatically. If profiles share a provider, choose once on the first ambiguous resume. The wrapper saves the provider and profile names by session ID in `$CODEX_HOME/.profile-picker/choices/`.

For scripts, pass the profile explicitly, for example `codex -p review exec "Review this diff"`. Use `-p default` for the base configuration.

## Update or remove

Run `./install.sh` again to update. Run `./install.sh --uninstall` to restore the previous command. Profiles, history and saved choices stay in place.

Tested on macOS with Codex CLI 0.178.0. The wrapper reads the session index in read-only mode. Its schema may change between CLI versions.
