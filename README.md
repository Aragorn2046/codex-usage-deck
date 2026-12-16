# Codex Usage Deck

Context tokens, usage limits and reset countdowns in a compact status bar for Codex CLI.

See how much room is left in the current conversation and when a reported allowance resets. A context window and a weekly limit measure different things.

```text
 Working  demo-model high  Plan 2/4  1m  Session 39,120 tokens
 CTX   ━━━━━━━━━━━━━──────────────────────────────  30% used  56,000 tokens left
 Week  ━━━━━━━━━━━━━━─────────────────────  41% used  reset in 1d 17h · 59% left
 5h    ━━━━━━━━━─────────────────────────────  23% used  reset in 38m · 77% left
```

## Try it locally

Use macOS or Linux with Python 3.11+, a recent tmux and an installed, signed-in Codex CLI. Run the demo before starting a live session. It uses fictional data.

```sh
git clone https://github.com/Aragorn2046/codex-usage-deck.git
cd codex-usage-deck
python3 -m codex_usage_deck --demo
```

## Install and launch

From the repository directory, install the command with [pipx](https://pipx.pypa.io/).

```sh
pipx install .
codex-usage-deck
```

Run `codex-usage-deck resume` to return to a conversation. Use `--help` for the available options. Start with a wide terminal and use one companion at a time.

F10 switches between the full and compact deck. Context counts apply to the active thread. Five-hour and weekly figures appear only when Codex reports those windows.

## Motion

The live terminal animates its highlights. To reduce motion, set `CODEX_DECK_MOTION=0` before launch. The offline demo stays still so you can inspect the layout.

## Optional Codex skill

The GitHub marketplace includes a companion skill for use inside a chat. Installing the skill leaves your terminal layout unchanged. Start the live panel with `codex-usage-deck`.

```sh
codex plugin marketplace add Aragorn2046/codex-flightdeck
codex plugin add codex-usage-deck@codex-terminal-tools
```

In a new conversation, try `$usage-guide`. Interpret the context and usage figures the user supplies from Codex CLI or Usage Deck.

## Data and limits

The companion runs locally. It reads the active session and displays data in your terminal. Anyone who can see that terminal may see conversation content. Use care with screen sharing. Your normal Codex account and network settings still apply.

Codex can change its status format and session records between releases. If the panel has no data, check the terminal width and the active session. Launch `codex` directly to use the standard interface.

## Development

```sh
python3 -m unittest discover -s tests
```

Remove the command with `pipx uninstall codex-usage-deck`.

## Credits

The interface takes inspiration from the Flightdeck, My Answers, Human in the Loop and Deck interfaces for Claude Code. The Codex implementation runs separately and needs no Claude installation.

## Related projects

- [Codex Flightdeck](https://github.com/Aragorn2046/codex-flightdeck)
- [Codex My Answers](https://github.com/Aragorn2046/codex-my-answers)
- [Codex My Tasks](https://github.com/Aragorn2046/codex-my-tasks)
- [Codex Usage Deck](https://github.com/Aragorn2046/codex-usage-deck)

Independent community software for Codex CLI. MIT licensed. See [LICENSE](LICENSE).
