---
name: usage-guide
description: Interpret the context and usage figures the user supplies from Codex CLI or Usage Deck.
---

Distinguish current context occupancy, cumulative token traffic and account limits. Identify whether each percentage describes usage or remaining capacity. Only subtract token counts from a matching window size. Treat missing data as unknown. Do not infer price, remaining requests or limits from token traffic.

Use information already available to the user in this conversation. Do not scan other sessions or open local history to fill gaps. If the user asks for the live terminal panel, explain that the separate command is `codex-usage-deck` and point to [the setup guide](https://github.com/Aragorn2046/codex-usage-deck). Never start a nested interactive client inside a tool call.
