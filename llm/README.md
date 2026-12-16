# LLM

[Ollama](https://ollama.com) in Docker, on this PC's NVIDIA GPU. It runs the LLM that the [metadata job](../metadata/README.md#the-title-and-description) asks for each video's title and description. It is free: nothing leaves the PC, and only downloading the model needs the internet.

- `ollama`: the server, at `http://ollama:11434` on the `autohighlights` Docker network that the [DB](../db/README.md) project creates. It isn't published on the PC, so it doesn't get in the way of another Ollama. The models live in the `autohighlights-llm_models` volume, so they survive `down`/`up`.
- `model`: downloads the model set in `metadata.llm.model` in `settings.toml`, if it isn't there yet, then exits.

The [orchestrator](../orchestrator/README.md) starts both before its checks, so there is nothing to run by hand. The first run after you change the model downloads it, which can take minutes.

## The model

`gemma4:e4b` takes 6.6 GB on disk. Loaded, it uses about 4.7 GB of the GPU's memory, and it writes a title and description in about 1 s. It loads at the first question, and unloads 1 minute after the last one, so the GPU is free for the next render.

It was chosen on 2026-12-16 by writing the titles and descriptions of 42 past matches with four models:

| Model | Answers refused | Stats given wrong | Descriptions that ask to like and subscribe |
|---|---|---|---|
| `gemma4:e4b` | 0 | 0 of 93 | 42 of 42 |
| `gemma3:4b` | 12 | none given | 37 of 42 |
| `qwen3.5:4b` | 21 | 4 of 38 | 35 of 42 |
| `ministral-3:3b` | 8 | 4 of 55 | 22 of 42 |

To try another one of [Ollama's library](https://ollama.com/library), set `metadata.llm.model`. It should fit in the GPU's free memory with Rocket League open, which uses about 3 GB.

## Setup

Docker Desktop with the WSL 2 backend, and an up to date NVIDIA driver. To make sure containers see the GPU:

```powershell
docker run --rm --gpus all --entrypoint nvidia-smi ollama/ollama:0.40.22
```

## By hand

From the `llm` folder, with the DB started and `LLM_MODEL` set to the model:

```bash
export LLM_MODEL=gemma4:e4b
docker compose exec ollama ollama list            # the models downloaded
docker compose exec ollama ollama rm <model>      # delete one that is no longer used
docker compose logs ollama
docker compose down                               # stop it (the models stay in the volume)
```
