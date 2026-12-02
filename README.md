# ComfyUI Doctor

A ComfyUI extension that checks a workflow, records exactly what it needs and moves it to another machine in a single file.

- **Analyze** a workflow: which custom nodes, models and input files it uses, and what is missing.
- **Lockfile**: write `comfy.lock.json` with node repositories, model files (with SHA-256) and environment info.
- **Export Pack**: download a ZIP with the workflow, lockfile, manifests and setup scripts.
- **Preflight**: check FFmpeg and the ComfyUI folder layout.
- **PRO export/import (`.doctor` files)**: put the workflow, custom nodes, models and input media into one encrypted package. On another machine, import it to install the missing nodes (git + pip), restore models and inputs, and load the workflow.

> Status: early development (v0.0.x). Formats and APIs may change between versions.

## Installation

```bash
cd ComfyUI/custom_nodes
git clone https://github.com/ProAccountBot/ComfyUI-Doctor.git
pip install -r ComfyUI-Doctor/requirements.txt
```

Use the same Python environment that runs ComfyUI. On the portable build, that is `python_embeded\python.exe -m pip install -r ...`.

Then restart ComfyUI and hard-refresh the browser (Ctrl+F5). A **DOCTOR** button appears in the bottom-right corner. In the browser console you should see `[ComfyUI-Doctor] UI loaded`.

**Requirements:** Python 3.10+, `requests`, `cryptography`, and `git` on PATH for installing nodes. FFmpeg is only needed for video workflows.

## Usage

Open the **DOCTOR** panel with the workflow you want to work with loaded in ComfyUI.

| Button | What it does |
| --- | --- |
| Analyze | Lists nodes, models, inputs and problems in the current workflow |
| Lockfile | Generates and downloads `comfy.lock.json` |
| Export Pack | Downloads a ZIP with the workflow, lockfile and setup scripts |
| Preflight | Checks FFmpeg and the ComfyUI folders |
| Экспорт/Сохранить (PRO) | Creates a `.doctor` package with everything the workflow needs |
| Импорт/Загрузить (PRO) | Opens a `.doctor` (or plain `.json`) file, shows the plan, then installs it |

### Import modes

Before anything is changed, the import shows a plan of the nodes, models and inputs it will install. You can then:

- **Full restore**: install custom nodes (`git clone` + `pip install -r requirements.txt`), copy models and inputs, then restart ComfyUI.
- **Inputs only** (API only, `mode=inputs_only`): restore only the input media and the workflow.
- **Protected models** (`protect_models`): keep models encrypted on disk and decrypt them into a temporary file only when ComfyUI loads them.

If the import fails partway, the files it already changed are restored from a backup.

## Security

- **Only import `.doctor` packages from people you trust.** An import runs `git clone` and `pip install` for the custom nodes listed in the package, which means it runs code from those repositories, like any node manager.
- The extension adds HTTP endpoints under `/doctor/*` to the ComfyUI server, and they have no authentication of their own. Don't expose ComfyUI to an untrusted network (`--listen` on a public interface) without an authenticating reverse proxy in front of it.
- **Encryption here is not DRM.** `.doctor` packages and protected models are encrypted with AES-GCM using scrypt-derived keys. The default key and the dev-lease mechanism are part of this open-source code, so treat the encryption as protection against casual copying and corruption, not against a determined user.

## Configuration

| Environment variable | Default | Description |
| --- | --- | --- |
| `COMFYUI_ROOT` | auto | Path to the ComfyUI root, if it cannot be detected |
| `COMFYUI_DOCTOR_ROOT` | auto | Path to this extension folder |
| `DOCTOR_HASH` | `1` | Calculate SHA-256 of models for the lockfile |
| `DOCTOR_HASH_MAX_GB` | — | Skip hashing files larger than this size |
| `DOCTOR_HASH_SKIP_MISSING` | `1` | Don't fail on missing files while hashing |
| `COMFYUI_DOCTOR_SKIP_RUNTIME_PATCH` | — | Disable the loader patch for protected models |

The extension keeps its runtime data (cache, staging, leases) in `.doctor_cache/` and `.doctor_staging/` inside its own folder. You can delete them while ComfyUI is stopped.

## Development

```bash
pip install -r requirements.txt pytest
pytest
```

The tests run without ComfyUI installed.

## License

[MIT](LICENSE)
