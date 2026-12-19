# Codex Usage Deck

Context tokens, usage limits and reset countdowns in a compact status bar for Codex CLI.

See how much room is left in the current conversation and when a reported allowance resets. A context window and a weekly limit measure different things.

```text
 Working  demo-model high  Plan 2/4  1m  Session 39,120 tokens     [F10 Compact]
 CTX   ━━━━━━━━━━━━━──────────────────────────────  30% used  56,000 tokens left
 Week  ━━━━━━━━━━━━━━─────────────────────  41% used  reset in 1d 17h · 59% left
 5h    ━━━━━━━━━─────────────────────────────  23% used  reset in 38m · 77% left
Cache tax  16,000 cached · 4,000 uncached · 80% hit
```

Usage Deck adds a moving activity marker while Codex is working. It uses spare space in the status row and leaves usage figures in place.

## Install the terminal tool

Use Python 3.11 or later, modern tmux and a signed-in Codex CLI on macOS or Linux. Install with [pipx](https://pipx.pypa.io/) from the tagged source.

```sh
pipx install git+https://github.com/Aragorn2046/codex-usage-deck.git@v0.3.0
codex-usage-deck --demo
codex-usage-deck
```

The offline demo uses fictional data. To resume an existing conversation, run `codex-usage-deck resume`. Use one companion at a time.

F10 switches between full and compact views. The usage row separates current context from account allowances.

## How to read Cache Tax

The latest hit rate is cached input divided by total input for one request. Uncached input includes fresh material. A low rate alone cannot tell you what caused a miss. The meter sends no keep-alive requests and makes no estimate of expiry or cost.

## Optional Codex skill

This companion skill works inside chat. Start the terminal command above for the live interface.

```sh
codex plugin marketplace add Aragorn2046/codex-flightdeck
codex plugin add codex-usage-deck@codex-terminal-tools
```

In a new conversation, try `$usage-guide`. Interpret the context and usage figures the user supplies from Codex CLI or Usage Deck.

## Privacy and compatibility

The panel reads local data for the current thread. Anyone who can see your screen may see conversation content. Your normal Codex account settings still apply. The tool adds no telemetry. Session records and terminal behavior can change between Codex releases. Some information appears only after the first turn.

Launch `codex` directly for the standard interface. Run `pipx uninstall codex-usage-deck` to remove the terminal command.

## Run from source

```sh
git clone https://github.com/Aragorn2046/codex-usage-deck.git
cd codex-usage-deck
python3 -m unittest discover -s tests
python3 -m codex_usage_deck --demo
```

The interface takes inspiration from the Flightdeck, My Answers, Human in the Loop and Deck interfaces for Claude Code. The Codex implementation runs separately and needs no Claude installation.

## Related projects

- [Codex Flightdeck](https://github.com/Aragorn2046/codex-flightdeck)
- [Codex My Answers](https://github.com/Aragorn2046/codex-my-answers)
- [Codex My Tasks](https://github.com/Aragorn2046/codex-my-tasks)
- [Codex Usage Deck](https://github.com/Aragorn2046/codex-usage-deck)
- [Codex Tabs](https://github.com/Aragorn2046/codex-tabs)
- [Codex History](https://github.com/Aragorn2046/codex-history)

Independent community software for Codex CLI. MIT licensed. See [LICENSE](LICENSE).
