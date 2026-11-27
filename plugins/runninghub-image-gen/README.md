# RunningHub Image Generation MCP

A dependency-free ZCode MCP server for RunningHub text-to-image models.

## Tools

- `generate_image` — submit a prompt, optionally wait, download results
- `check_task` — resume/query a RunningHub `taskId`
- `list_models` — show supported models and capabilities

## Models

- `qwen-image-3.0` — fast illustration/creative default, supports 1–6 images per task
- `seedream-v5-pro` — prefer for realistic or documentary photography; 1K/2K output

## Secret setup

The server reads `RUNNINGHUB_API_KEY` from the process environment, falling back to the Windows user environment. Set it once in PowerShell without writing it into the repository:

```powershell
[Environment]::SetEnvironmentVariable("RUNNINGHUB_API_KEY", "your-key", "User")
```

Restart ZCode after setting or changing the key.

## Optional environment

- `RUNNINGHUB_API_HOST` — defaults to `https://www.runninghub.ai`
- `RUNNINGHUB_OUTPUT_DIR` — defaults to `./output/runninghub`

## Smoke test

```text
Use RunningHub to generate a 1280x720 warm editorial photo of a quiet tea house in Hangzhou at sunrise. No text or watermark.
```

Expected: `generate_image` returns a successful task, an image URL, and a downloaded local file path.
