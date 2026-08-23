# SolLuna Supervisor

Windows-only, preview-first supervisor for clean local Git workspaces. It gives a fresh, bounded Luna context an immutable Markdown handoff and uses read-only Sol reviews to size and gate continuation. Projects start paused; no scheduler or live model call is performed by installation.

Runtime data defaults to `%LOCALAPPDATA%\SolLuna`. Configure projects with TOML and register them with `solluna register --config project.toml --handoff handoff.md`.
