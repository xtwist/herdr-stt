# Herdr STT

Dictate into any [Herdr](https://herdr.dev/) pane. Press **Ctrl+Alt+V** to record, speak, then press it again to insert the transcript into the pane where you started. Speech recognition runs locally with Whisper or GigaAM v4.

[Quick start](#quick-start) · [Models](#models) · [Configuration](#configuration) · [Optional Qwen](#optional-qwen) · [Idle memory](#idle-memory)

## Quick start

You need Linux with a systemd user session, PipeWire (`pw-record`), Herdr 0.8.2+, Rust 1.88+, and `uv`. The installer uses `uv` to get Python 3.12 and builds locally. An NVIDIA GPU is optional.

```sh
herdr plugin install xtwist/herdr-stt
herdr plugin action invoke herdr.stt.setup
```

1. Focus the Herdr pane where you want to type.
2. Press **Ctrl+Alt+V** and speak into the default PipeWire microphone.
3. Press **Ctrl+Alt+V** again. The text appears in the original pane, ready to edit or send.

Setup creates the plugin config, prepares the user services, and adds the shortcut. If the key is already in use, choose a free key for the `herdr.stt.toggle` action in Herdr's config. You can also run `herdr plugin action invoke herdr.stt.toggle` from the target pane. The model downloads on first use. On supported desktops, the tray icon shows recording, transcription, and the latest result.

For a local checkout, run `./scripts/install-local.sh` from the repository. It also links `herdr-stt` in `~/.local/bin`. For a GitHub-managed install, the CLI is `bin/herdr-stt` in the plugin directory. Find that directory with `herdr plugin list --plugin herdr.stt --json` (the `plugin_root` field).

## Models

| Model | Good fit | Config name |
| --- | --- | --- |
| **Whisper large-v3-turbo** | Multilingual dictation, with language selection, prompts, and hotwords | `large-v3-turbo` (default) |
| **GigaAM v4 RNN-T** | Russian and English dictation, including mixed speech | `gigaam-v4-rnnt` |

The installer detects NVIDIA CUDA. Set `HERDR_STT_ACCELERATOR=cpu` or `cuda` before installation to choose explicitly. With CUDA selected, `cpu_fallback` allows startup on CPU if the model fails to load on the GPU.

### Use GigaAM v4

Install the system `ffmpeg` package, which provides `ffmpeg` and `ffprobe`. Add the GigaAM dependencies when installing or updating the plugin.

```sh
HERDR_STT_GIGAAM=1 herdr plugin install xtwist/herdr-stt
herdr plugin action invoke herdr.stt.setup
```

For a local checkout, use `HERDR_STT_GIGAAM=1 ./scripts/install-local.sh`. Keep the same flag when updating that install.

Open `config.toml` in the directory printed by `herdr plugin config-dir herdr.stt`. Set `name = "gigaam-v4-rnnt"` in the existing `[model]` section. Use `device = "cuda"` for an NVIDIA setup or `device = "cpu"` for CPU. Apply it with `herdr plugin action invoke herdr.stt.reload`.

GigaAM automatically recognizes Russian and English. Use `language = "auto"` in profiles for mixed speech. GigaAM uses its own speech segmentation for long recordings. Whisper prompts, hotwords, beam settings, and confidence scores are specific to Whisper. To switch back, set the model name to `large-v3-turbo` and reload. [GigaAM model documentation](https://huggingface.co/ai-sage/GigaAM-v4)

## Configuration

```sh
herdr plugin config-dir herdr.stt
herdr plugin action invoke herdr.stt.reload
```

Edit the generated `config.toml` and run the reload action to apply changes. See [config.example.toml](config.example.toml) for all settings.

| Section | What you can change |
| --- | --- |
| `[model]` | Recognition model, device, and CPU fallback |
| `[audio]` | PipeWire input and maximum recording length |
| `[context]` and `[vocabulary]` | Language, project profiles, glossary, and repository terms |
| `[history]` | Local transcript history and retention |
| `[correction]` | Optional Qwen text correction |

The [context guide](docs/context.md) explains profiles and how to bind them to project directories. By default, audio and text are processed locally. Microphone audio is temporary, and transcript history can be turned off with `[history].enabled = false`.

### Voice commands

| Say | Action |
| --- | --- |
| `отправь промпт …` / `send prompt …` | Insert and submit a prompt |
| `запусти промпт` / `run prompt` | Submit what is already in the pane |
| `режим планирования` / `plan mode` | Enable Codex Plan mode |
| `планирование …` | Enable Plan mode and insert the rest as a draft |
| `переключись на воркспейс …` / `switch to workspace …` | Switch to a named workspace |

Ordinary dictation inserts editable text. For duplicate workspace names, say `переключись на воркспейс номер 14` using the displayed number.

## Optional Qwen

A fresh install has correction disabled and downloads only the selected speech model on first use. You can use either speech model on its own.

To opt in, run `herdr-stt corrector install` (`bin/herdr-stt corrector install` from the plugin directory for a GitHub-managed install). Set `enabled = true` in `[correction]` and reload. The managed Qwen3-4B service starts when correction is needed. It can use project terms and context to suggest small edits to ordinary dictation. Voice commands use the recognized text with deterministic normalization. See the [example config](config.example.toml) for the trigger, idle timeout, and OpenAI-compatible backend settings.

To disable correction, set `enabled = false` in `[correction]` and reload. That stops the plugin-managed Qwen service. The downloaded model stays available for later use.

## Idle memory

Measured on Ubuntu 24.04 with an NVIDIA GeForce RTX 2060 SUPER (8 GiB). Each CUDA speech worker ran by itself with correction disabled and transcribed the same 11.29-second Russian clip. VRAM is per process from `nvidia-smi`. Host RAM is process RSS from `/proc/PID/status`. All figures are in MiB.

| Speech worker | VRAM after load | Idle VRAM after transcription | Idle host RAM after transcription |
| --- | ---: | ---: | ---: |
| Whisper large-v3-turbo (`int8_float16`) | 1,146 | 1,224 | 1,223 |
| GigaAM v4 RNN-T (FP16 encoder) | 588 | 656 | 1,834 |

The idle readings matched at 5, 15, and 30 seconds. On this setup GigaAM held **568 MiB less VRAM (46%)** and 611 MiB more host RAM after transcription.

The managed Qwen3-4B Q4_K_M process (2,048-token context, all layers on GPU) held **2,795 MiB VRAM** while awake and **42 MiB VRAM** after its 120-second sleep timeout. These readings are separate from the speech worker totals. Stopping the managed service frees its remaining allocation.

## Troubleshooting

| If you see this | Try this |
| --- | --- |
| Shortcut does nothing | Run `herdr plugin action invoke herdr.stt.setup` and check for a key conflict. |
| Wrong microphone | Check the PipeWire default input with `wpctl status` or set `[audio].target`. |
| Model fails to load | Run `herdr-stt doctor` and check `journalctl --user -u herdr-stt.service -e`. |
| You need the last transcript | Run `herdr-stt last` or open the tray menu. |

Run `herdr-stt transcribe recording.wav` to try a model on an audio file. Run `herdr-stt benchmark corpus.jsonl --output report.json` to compare recognition, normalization, and optional correction on a reference corpus. A corpus line contains an audio path and reference text, for example `{"audio":"samples/001.wav","reference":"Проверь Redis lookup."}`.

## Project links

- [Architecture](docs/architecture.md) and [verification](docs/verification.md)
- [Build, publish, update, and remove](docs/publishing.md)
- [Changelog](CHANGELOG.md) and [MIT license](LICENSE)
