# antigravity-free

Run Google's Antigravity CLI with your own local model or an OpenAI-compatible provider.
The loopback proxy translates the Gemini API into Chat Completions. It
shuts down when the CLI exits.

## Install

Install [Antigravity CLI (`agy`)](https://antigravity.google/docs/cli) and Python 3.9 or newer. This package has no runtime Python dependencies.

```bash
git clone https://github.com/zaid-wa-ai-172/Free-antigravity.git
cd Free-antigravity
pipx install .
```

Or run `python -m pip install .` in a virtual environment.

## Local dashboard

Already installed? From your clone, run `git pull` and `pipx install --force .`
(or rerun the pip install command in your virtual environment).

```bash
antigravity-free dashboard
```

This starts a browser-based setup dashboard at `http://127.0.0.1:8769/` on
**your computer**, separate from the CLI proxy. It opens the browser if available.
Choose a provider and model, then copy the generated launch command into your
terminal. Hosted provider keys go in your terminal environment, not in the
browser. The dashboard does not run the CLI, check keys, or send prompts.
It has no runtime dependencies and makes no external requests on its own.

Use `--no-open` to print the URL only, or `--port 0` to pick an available port.
Press Ctrl+C in the dashboard terminal to stop it. It is not a hosted website.

## Telegram bot

Run coding tasks from your phone through **your own Telegram bot**. The bot runs
in the foreground on your computer and turns each message into a `Antigravity` CLI
task. It can make edits, not just answer questions. Text, voice notes, file
attachments, group chats, and conversation history all work. The dashboard and
regular `run` command work as before.

1. Create a dedicated bot with [@BotFather](https://t.me/BotFather) using `/newbot`.
   Keep the token private. Use a separate bot for each runner.
2. Find your own **numeric Telegram user ID**, not your username. If you use a
   third-party lookup bot such as [@userinfobot](https://t.me/userinfobot), do not
   send it your bot token. The runner accepts only messages from that numeric
   user ID; in a private chat the chat id must match it too.
3. Update this package, then set `TELEGRAM_BOT_TOKEN` and
   `TELEGRAM_ALLOWED_USER_ID` in the terminal that will run the bot. Start the
   runner with the absolute path to a dedicated project copy and an installed,
   tool-capable model. It prints the workspace and mode on startup.

Bash example (change the example ID, path, and model):

```bash
read -r -s -p 'BotFather token: ' TELEGRAM_BOT_TOKEN; echo
export TELEGRAM_BOT_TOKEN
export TELEGRAM_ALLOWED_USER_ID=123456789
antigravity-free telegram --workspace /absolute/path/to/project-copy --provider ollama --model qwen3-coder:30b
```

PowerShell 7.2+ uses `$env:TELEGRAM_BOT_TOKEN = Read-Host 'BotFather token' -MaskInput`
and `$env:TELEGRAM_ALLOWED_USER_ID = '123456789'`. Use a Windows path such as
`--workspace 'C:\Users\you\project-copy'`. If the native CLI is only found
through a `.cmd` wrapper, pass the native `.exe` path with `--cli-binary`.
Check your CLI's platform requirements. Native Windows and macOS have not yet
been tested with this feature.

4. While the runner is on, open the new bot's DM, tap Start, and send a text
   coding task. Example: `Add a short project description to README.md.` Use a
   disposable copy and review changes before merging. Ctrl+C stops polling.

### What the bot accepts

| Input | Behavior |
| --- | --- |
| Text | Runs as a coding task in the workspace. |
| Voice note | Transcribed first, then run as a task. Needs a transcription provider (see below). |
| File or photo | Saved into `<workspace>/telegram-inbox/` and named in the task, so the CLI can open it. Limit 20 MB; code, text, data, PDF, image, and archive types only. |
| Group chat | Only chat IDs you list with `--allowed-chat` or `TELEGRAM_ALLOWED_CHAT_IDS`. In a group the bot answers only when you @mention it or reply to one of its messages, and only messages from your own numeric user ID are accepted. |

### Commands

| Command | Behavior |
| --- | --- |
| `/help` | What the bot can do. |
| `/new` | Start a fresh conversation. Earlier messages stay on disk but are not sent again. |
| `/stats` | Active task, queued tasks, conversation and turn counts. |
| `/stop` | Cancel the running task. Reply to one of the bot's messages with `/stop` to cancel only that request. |
| `/clear` | Forget this chat's conversations and delete their messages. Reply with `/clear` to forget only that message. |

Commands work as `/name` or `/name@yourbot` in groups. While a task runs the bot
keeps listening, so `/stop` and `/stats` answer immediately.

### Conversation history

Each chat keeps one conversation, so a follow-up like "now add a test for that"
sees the earlier turns. History is one JSON file in your user state folder
(`~/.local/state/telegram-bot/history.json` on Linux and macOS,
`%LOCALAPPDATA%\telegram-bot\history.json` on Windows) unless you pass
`--state-dir`. The last `--history-turns` turns (default 40) go with each task.
`/new` starts over without deleting anything; `/clear` deletes the stored
history and its messages in the chat.

### Voice notes

Voice notes stay off until you name a provider. Telegram sends them as OGG/Opus.

```bash
# Hosted OpenAI-compatible transcription endpoint
export TELEGRAM_VOICE_PROVIDER=groq            # or openai, together
export GROQ_API_KEY=...                        # or OPENAI_API_KEY / TOGETHER_API_KEY
export TELEGRAM_VOICE_MODEL=whisper-large-v3   # optional; provider default otherwise

# Or local Whisper: no key, and the audio never leaves your machine
pip install faster-whisper                     # or openai-whisper, which needs ffmpeg
export TELEGRAM_VOICE_PROVIDER=local
export TELEGRAM_VOICE_MODEL=small
```

`--voice groq` does the same as the environment variable. `TELEGRAM_VOICE_API_KEY`
overrides the provider key, and `TELEGRAM_VOICE_BASE_URL` points at any other
OpenAI-compatible endpoint. With voice off the bot says voice notes are
disabled instead of failing silently. NVIDIA NIM's hosted Whisper speaks gRPC
only, so it is not wired in here; a self-hosted NIM container that exposes
`/v1/audio/transcriptions` works through `TELEGRAM_VOICE_BASE_URL` with
`TELEGRAM_VOICE_PROVIDER=openai`.

**This grants file-edit access to that Telegram account.** Keep the bot token
and your Telegram account private. The bridge does not save or log the token,
and does not pass it to the coding CLI. Do not put the token in source, the
workspace, a CLI argument, a bot message, or your screenshots. A file you send
the bot is written into the workspace inbox, so treat it as part of the project. Rotate a leaked
token in BotFather. No task runs from an unauthorized sender or group, and no
Telegram text is passed directly to a shell. The model still chooses what local
operations to attempt, so use only a trusted project copy without secrets.
The workspace cannot be your home directory or a drive root and must not contain
symlinks, hard links, mounted subdirectories, or special files.

| Mode | Where | Restrictions |
| --- | --- | --- |
| Default | Linux tested; Windows/macOS not yet tested | Native CLI guardrails. `--workspace` sets the starting project; this mode is **not OS-isolated** and should not be treated as a file boundary. |
| `--isolated` | Linux with `bubblewrap` and `socat`; no separate macOS/Windows support | The CLI sees the selected writable project, read-only system runtime files, and fresh temporary state. It cannot see your host home or connect directly to the network; the runner relays only to its configured model proxy. If isolation cannot start, the bot doesn't fall back. |

Antigravity runs in `accept-edits` mode with non-workspace access disabled
and permits file reads and edits only. The bot does not run shell commands,
access the web through agent tools, or run tests. Review changes and run tests locally.

For the Linux mode, install the system packages `bubblewrap` and `socat`, then
append `--isolated`. Use `--cli-binary /absolute/path/to/vendor-binary` if the
runner cannot find the native Linux binary behind your normal launcher.

Reuse the same `--provider`, `--model`, `--upstream` and `--key-env` options as
`run`. Telegram carries your prompts and replies even with Ollama. A hosted
model provider also receives task context and tool results, which can include
project content. Use a local model to keep model inference on your computer,
and don't send sensitive work through Telegram if that isn't allowed.

## Run

Start Ollama if it is not already running, then use a tool-capable model:

```bash
ollama pull qwen3-coder:30b
antigravity-free run --provider ollama --model qwen3-coder:30b
```

For a hosted provider, put your own key in its environment variable (see the
provider table) before running:

```bash
antigravity-free run --provider groq --model llama-3.3-70b-versatile
```

For any other Chat Completions endpoint:

```bash
antigravity-free run --provider custom --upstream http://localhost:8000/v1 --model my-model
```

Add `--key-env MY_API_KEY` when a custom endpoint requires a key. Model IDs in
these examples are examples, not an availability or price guarantee. Use
`antigravity-free models` for more examples, and confirm pricing and current models
with your provider before use.

Anything after `--` goes to `agy`. The launcher does not change Antigravity's
normal permission prompts or add permission-bypass flags.

The launcher hands `agy` a session-only settings file with `modelProvider: "gemini"`
and your selected model. The file is removed on exit. Your normal Antigravity
settings are not edited. The launcher sets a loopback `GOOGLE_GEMINI_BASE_URL` and
a per-run proxy token in `GEMINI_API_KEY` for the child process. See
[Google's custom Gemini endpoint documentation](https://antigravity.google/docs/gemini-api).

The proxy accepts Gemini `generateContent` and `streamGenerateContent` requests,
including system instructions, function calls and results. The upstream model
must support tools for `agy` to use them. This targets `agy`, not the desktop app,
and does not implement all Gemini features.

## Providers

| id | kind | key | base URL |
| --- | --- | --- | --- |
| `ollama` | local | none | `http://localhost:11434/v1` |
| `lmstudio` | local | none | `http://localhost:1234/v1` |
| `llamacpp` | local | none | `http://localhost:8080/v1` |
| `groq` | free tier | `GROQ_API_KEY` | `https://api.groq.com/openai/v1` |
| `cerebras` | free tier | `CEREBRAS_API_KEY` | `https://api.cerebras.ai/v1` |
| `nvidia_nim` | free credits | `NVIDIA_NIM_API_KEY` | `https://integrate.api.nvidia.com/v1` |
| `openrouter` | free models | `OPENROUTER_API_KEY` | `https://openrouter.ai/api/v1` |
| `gemini` | free tier | `GEMINI_API_KEY` | `https://generativelanguage.googleapis.com/v1beta/openai` |
| `mistral` | free tier | `MISTRAL_API_KEY` | `https://api.mistral.ai/v1` |
| `custom` | anything | `--key-env` | `--upstream` |

## What this is not

Use your own API key or a local model. This is not a subscription bridge. It does
not reuse subscription credentials, impersonate any client, or bypass paid limits,
quotas or rate limits. Provider terms and pricing still apply. This is an
independent project, not affiliated with Google. Licensed under MIT.

The proxy listens on loopback only and checks a local token before forwarding
requests. Cloud requests send prompts, context, and tool results
to the selected provider; read its data policies before sending sensitive code.
Provider keys are loaded from environment variables, not from launcher arguments.
The launcher sets a per-run token for the local client and removes known upstream
key variables, plus any specified `--key-env`, from the child process environment.

## Test

```bash
python -m unittest discover -s tests -t .
python -m pip install .
python tests/e2e_antigravity.py
```

The end-to-end test runs the installed launcher and Antigravity CLI 1.6.0 against a
local stub. It checks the model ID, shell tool call, tool result round trip,
and streamed answer. No live provider accounts or API keys are needed for CI.
The test does not establish compatibility with every real backend or model.
