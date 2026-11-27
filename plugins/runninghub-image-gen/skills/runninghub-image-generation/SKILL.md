---
name: runninghub-image-generation
description: Generate images with RunningHub using the bundled MCP tools. Use when the user asks for AI image generation, visual assets, hero images, photography, or illustrations and wants RunningHub as the provider.
---

# RunningHub Image Generation

Use the `runninghub-image` MCP server tools.

## Workflow

1. Translate the visual request into a production prompt with subject, environment, lighting, composition, style, palette, and constraints.
2. Call `generate_image`:
   - For realistic photography prefer `model: "seedream-v5-pro"` and describe a real camera, natural/overcast light, ordinary framing, true-to-life color, subtle sensor noise, and explicitly avoid HDR, cinematic grading, teal-orange palettes, glowing mist, text/signage and close-up faces.
   - Use `qwen-image-3.0` for Chinese/English illustration or when up to 6 variations are useful.
   - Choose dimensions that match the destination layout.
   - Include `no text, no watermark, no logo` unless text is explicitly requested.
3. Inspect downloaded image files before reporting success. If a result is unsuitable, make one targeted prompt change rather than regenerating blindly.
4. Move selected project assets into the appropriate project asset directory and update consuming code.
5. Report the saved paths, model, dimensions, and a concise summary of the prompt.

## Reliability

- `generate_image` waits and downloads by default. Set `wait: false` for a background task.
- Use `check_task` with the returned `taskId` to continue a task that timed out.
- Never ask the user to paste an API key into chat. The server reads `RUNNINGHUB_API_KEY` from the process or Windows user environment.
- Never place the API key in source files, manifests, prompts, or generated images.
