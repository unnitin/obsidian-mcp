# Quick Start

## Requirements

- Python 3.12+ and [uv](https://astral.sh/uv)
- macOS (Apple Silicon recommended)

---

## 1. Install

```bash
git clone https://github.com/unnitin/obsidian-mcp.git
cd obsidian-mcp
bash scripts/install.sh
```

---

## 2. Connect to Claude

Add this to `~/Library/Application Support/Claude/claude_desktop_config.json`:

```json
{
  "mcpServers": {
    "obsidian-search": {
      "command": "uv",
      "args": [
        "run", "--project", "/path/to/obsidian-mcp/packages/backend",
        "python", "-m", "obsidian_search.mcp.server"
      ],
      "env": { "VAULT_PATH": "/path/to/your/vault" }
    }
  }
}
```

Restart Claude Desktop. It starts the server itself: the first start downloads
the embedding model (~130 MB, one-time) and indexes your vault.

---

## Verify

Ask Claude: *"How many documents are in my vault index?"* It answers with the
`get_index_status` tool. If Claude shows no obsidian-search tools, check
`~/Library/Logs/obsidian-search-mcp.log`.

---

## Mac mini setup (always-on server)

### How it works

```
  MacBook / iPad / iPhone
  ┌────────────────────────────────┐
  │  Obsidian app                  │
  │  iCloud Drive syncs vault ─────┼──► iCloud
  └────────────────────────────────┘         │
                                             │ syncs
  Mac mini (always on, local network)        ▼
  ┌────────────────────────────────┐   iCloud Drive
  │  iCloud Drive syncs vault ◄────┼──────────────
  │  obsidian-search MCP server    │
  │    • indexes your vault        │
  │    • started over SSH          │
  └────────────────────────────────┘
                             ▲
                             │ ssh (stdio MCP)
                    Claude Desktop on another Mac
```

The **Python MCP server runs on the Mac mini**: not in iCloud, not on Obsidian's
servers. Claude Desktop on another Mac starts it there over SSH. It reads your
vault from the local iCloud Drive folder (which macOS syncs for you) and builds
a local vector index. Everything stays on your own hardware.

---

### Step-by-step

#### 1. Find your iCloud vault path

Obsidian vaults stored in iCloud live inside a folder with spaces in the path. Find yours:

```bash
ls "$HOME/Library/Mobile Documents/iCloud~md~obsidian/Documents/"
```

You'll see your vault name listed. Your full vault path is:

```
/Users/yourname/Library/Mobile Documents/iCloud~md~obsidian/Documents/YourVaultName
```

Always wrap this path in quotes in shell commands because of the space in `Mobile Documents`.

#### 2. Install the backend on the Mac mini

```bash
git clone https://github.com/unnitin/obsidian-mcp.git
cd obsidian-mcp
bash scripts/install.sh
```

#### 3. Prevent the Mac mini from sleeping

SSH can't reach the Mac mini while it sleeps. Disable sleep for the power adapter:

```bash
sudo pmset -c sleep 0 disksleep 0
```

Or via **System Settings → Energy → Power Adapter → "Prevent automatic sleeping when the display is off" → On**.

#### 4. Turn on SSH

On the Mac mini: **System Settings → General → Sharing → Remote Login** → On.

#### 5. Find the Mac mini's local IP

```bash
ipconfig getifaddr en0    # Wi-Fi
ipconfig getifaddr en1    # Ethernet (use whichever shows an IP)
```

Example result: `192.168.1.42`

#### 6. Log in with a key

Claude Desktop can't answer a password prompt. From the other Mac:

```bash
ssh-copy-id yourname@192.168.1.42
ssh yourname@192.168.1.42 true    # must return without asking for anything
```

#### 7. Configure Claude Desktop on other Macs

In `~/Library/Application Support/Claude/claude_desktop_config.json`:

```json
{
  "mcpServers": {
    "obsidian-search": {
      "command": "ssh",
      "args": [
        "yourname@192.168.1.42",
        "VAULT_PATH='/Users/yourname/Library/Mobile Documents/iCloud~md~obsidian/Documents/YourVaultName' /Users/yourname/.local/bin/uv run --project /Users/yourname/obsidian-mcp/packages/backend python -m obsidian_search.mcp.server"
      ]
    }
  }
}
```

The SSH session doesn't read your shell profile, hence the full path to `uv` and
the vault path on the command line. If `uv` is elsewhere, find it with `which uv`
on the Mac mini.

Alternatively, run Claude Desktop on the Mac mini itself with the config from step 2.

#### 8. Verify everything

Restart Claude Desktop on the other Mac and ask: *"How many documents are in my
vault index?"* If no obsidian-search tools appear, check
`~/Library/Logs/obsidian-search-mcp.log` on the Mac mini.
