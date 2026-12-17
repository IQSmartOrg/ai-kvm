# ai-kvm: notes for Claude Code

- Never add Claude as an author or co-author: no `Co-Authored-By: Claude ...` trailer in commits
  and no "Generated with Claude Code" line in pull requests or issues.
- Run every repo command through uv: `uv sync --dev`, `uv run ...`.
- Before committing: `uv run pre-commit run --all-files` and
  `uv run python -m unittest discover -s tests` must pass.
