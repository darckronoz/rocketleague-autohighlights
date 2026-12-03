On this folder I will build the proof of concept, we need to do the main steps to see if it will work

the most important part of this PoC is the renderer working

so what I need here

a cli script that looks for a match on ballchasing with a player name as parameter
and writes the download url on a file

then an automation to convert that url into a final video (this is the important part that must work)


## Replay downloader

`download_replay.py` finds the most recent **ranked doubles** replay with at least one **pro player** played in the **last 7 days** on ballchasing.com and downloads it to `PoC/output/` (ignored by git):

- `<replay_id>.replay`: the replay file
- `<replay_id>.json`: the replay details (teams, players, stats). Each player has a `pro` flag (`true` for pro players).

### Setup

1. Log in with Steam on https://ballchasing.com and generate an API token on https://ballchasing.com/upload
2. From the `PoC` folder:

```bash
cp .env.example .env              # then paste your token in BALLCHASING_API_TOKEN
python -m venv .venv
source .venv/bin/activate         # Windows: .venv\Scripts\activate
pip install -r requirements.txt
```

### Run

```bash
python download_replay.py
```

## Replay loader

`renderer/load_replay.py` loads a `.replay` file into Rocket League and starts playing it. It sends commands over BakkesMod rcon to our own BakkesMod plugin (`renderer/plugin/ReplayLoader.cpp`), which loads the file and reports its state in `%APPDATA%\bakkesmod\bakkesmod\data\replayloader_status.json`.

It runs on **Windows** (PowerShell or cmd), not WSL, because BakkesMod rcon only listens on the Windows localhost.

### One-time setup

1. In Visual Studio Installer, modify your Visual Studio install and tick **Desktop development with C++**.
2. Build and install the plugin. This copies `ReplayLoader.dll` into the BakkesMod plugins folder and allows the `ah_load_replay` command over rcon:

```powershell
PoC\renderer\plugin\build.bat
```

3. Create a Windows venv from the `PoC` folder:

```powershell
python -m venv .venv-win
.venv-win\Scripts\pip install -r requirements.txt
```

### Run

Open Rocket League with BakkesMod injected and stay at the main menu, then from the `PoC` folder:

```powershell
.venv-win\Scripts\python renderer\load_replay.py output\<replay_id>.replay
```

It exits once the replay is playing, or with an error message if it could not load it.
