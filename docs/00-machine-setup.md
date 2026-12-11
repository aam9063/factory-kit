# 00. Machine setup (once)

Assumes Gentle AI and your runtimes (Claude Code, Codex, Pi, etc.) are already installed and configured.

## 1. Check Gentle AI

```bash
gentle-ai doctor              # read-only health check
gentle-ai review mode status  # RDD is ON by default
```

To turn RDD off: `gentle-ai review mode disable`.

## 2. Install the kit

```bash
git clone <your-repo-url> ~/factory-kit
chmod +x ~/factory-kit/bin/factory
mkdir -p ~/.local/bin && ln -s ~/factory-kit/bin/factory ~/.local/bin/factory
factory version
```

Requires Python 3 (standard library only). If `~/.local/bin` is not on your PATH, add it in `.bashrc` or `.zshrc`.

## 3. Personal rules (optional)

Preferences you want in every project go in each runtime's global file, not in the kit: `~/.claude/CLAUDE.md`, `~/.codex/AGENTS.md`, etc. Keep them minimal so they do not fight the project's AGENTS.md.

## 4. Put the kit in Git

It is your own repo. Run `git init`, create a remote and push. Anything you improve there propagates with `factory sync`.
