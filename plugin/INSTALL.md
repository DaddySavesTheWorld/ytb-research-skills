# Install once for future Codex chats

This repository includes a native Codex plugin named `youtube-research` in marketplace `daddysaves-research`. One global entry point routes to the eleven bundled research and writing workflows, avoiding generic global skill names such as `research` and `script`.

Run these commands with Codex on the computer whose Codex installation you want to configure; no manual repository clone is required:

```bash
codex plugin marketplace add DaddySavesTheWorld/ytb-research-skills --ref setup/codex-youtube-research-plugin
codex plugin add youtube-research@daddysaves-research
codex plugin list --json
```

The setup branch contains the marketplace package. For an immutable installation, replace the `--ref` value with a reviewed full commit SHA. Open a new Codex chat after installation and ask for YouTube research or invoke the installed `youtube-research` skill.

The plugin must show as installed/enabled in that Codex installation before claiming setup is complete. A Cloud session whose global `.codex` settings are mounted read-only cannot perform this persistent installation for you. Installing files in a temporary Cloud workspace does not make them globally available. The commands above configure the Codex installation where they run; separate installations/accounts may need their own setup.

The first requested workflow that needs Python/media tools creates or reuses a dedicated writable runtime at the reviewed safety revision `35e17c0cbcd6877405e84efb101d1701b3b5cef4`. Dependencies are installed there, not into the plugin cache. Writing/planning can use the instructions without installing media packages.

The YouTube API key, Canva connection, optional sound tooling and recurring schedules are separate setup items. Private profiles and reports remain with the selected workspace; the plugin does not synchronize them across chats on different machines.
