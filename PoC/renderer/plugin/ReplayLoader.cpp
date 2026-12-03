// ReplayLoader: BakkesMod plugin that loads a .replay file on request.
//
// Commands (must be whitelisted in bakkesmod/data/rcon_commands.cfg to use over rcon):
//   ah_load_replay "<absolute path to .replay>" [hold]
//       With "hold", playback is paused on its first frame until ah_release.
//   ah_release
//       Resume a replay paused by ah_load_replay ... hold.
//
// Every 0.5 s it writes bakkesmod/data/replayloader_status.json so external
// tools can tell whether the replay is loaded and playing. load_count increases
// with every ah_load_replay, so a caller can tell its own result from older ones.

#include <bakkesmod/plugin/bakkesmodplugin.h>
#include <bakkesmod/wrappers/includes.h>
#include <bakkesmod/wrappers/GameObject/ReplayManagerWrapper.h>

#include <chrono>
#include <filesystem>
#include <fstream>
#include <sstream>
#include <string>
#include <system_error>

namespace {

constexpr const char* kLoadCommand = "ah_load_replay";
constexpr const char* kReleaseCommand = "ah_release";
constexpr const char* kTickEvent = "Function Engine.GameViewportClient.Tick";
constexpr const char* kStatusFileName = "replayloader_status.json";
constexpr auto kStatusInterval = std::chrono::milliseconds(500);

std::string JsonEscape(const std::string& value)
{
    std::string out;
    for (const char c : value) {
        if (c == '"' || c == '\\') {
            out += '\\';
            out += c;
        } else if (static_cast<unsigned char>(c) >= 0x20) {
            out += c;
        }
    }
    return out;
}

double UnixTimeSeconds()
{
    using namespace std::chrono;
    return duration<double>(system_clock::now().time_since_epoch()).count();
}

}  // namespace

class ReplayLoader : public BakkesMod::Plugin::BakkesModPlugin
{
public:
    void onLoad() override;
    void onUnload() override;

private:
    void Load(const std::string& path, bool hold);
    void Release();
    void ApplyPendingHold();
    void OnTick();
    void WriteStatus();
    ReplayViewerDataWrapper Viewer();

    int loadCount_ = 0;
    bool holdPending_ = false;
    std::string lastEvent_ = "idle";
    std::string requestedFile_;
    std::chrono::steady_clock::time_point lastStatusWrite_{};
};

BAKKESMOD_PLUGIN(ReplayLoader, "Replay loader for rocketleague-autohighlights", "0.1", PLUGINTYPE_REPLAY)

void ReplayLoader::onLoad()
{
    // rcon commands may arrive off the game thread; game state is only touched on it.
    cvarManager->registerNotifier(kLoadCommand, [this](std::vector<std::string> args) {
        const std::string path = args.size() > 1 ? args[1] : "";
        const bool hold = args.size() > 2 && args[2] == "hold";
        gameWrapper->Execute([this, path, hold](GameWrapper*) { Load(path, hold); });
    }, "Load and play a replay file: ah_load_replay \"<absolute path>\" [hold]", PERMISSION_ALL);

    cvarManager->registerNotifier(kReleaseCommand, [this](std::vector<std::string>) {
        gameWrapper->Execute([this](GameWrapper*) { Release(); });
    }, "Resume a replay held on its first frame by ah_load_replay ... hold", PERMISSION_ALL);

    // A hooked event instead of a self-rescheduling SetTimeout, so unloading the plugin is clean.
    gameWrapper->HookEvent(kTickEvent, [this](std::string) { OnTick(); });
}

void ReplayLoader::onUnload()
{
    gameWrapper->UnhookEvent(kTickEvent);
}

ReplayViewerDataWrapper ReplayLoader::Viewer()
{
    auto controller = gameWrapper->GetPlayerController();
    if (!controller) return ReplayViewerDataWrapper(0);
    auto hud = controller.GetSpectatorHud();
    if (!hud) return ReplayViewerDataWrapper(0);
    return hud.GetViewerData();
}

void ReplayLoader::Load(const std::string& path, bool hold)
{
    ++loadCount_;
    requestedFile_ = path;
    holdPending_ = false;
    std::error_code ec;
    if (path.empty()) {
        lastEvent_ = "error: missing path";
    } else if (!std::filesystem::is_regular_file(path, ec)) {
        lastEvent_ = "error: file not found";
    } else if (auto replayManager = gameWrapper->GetReplayManagerWrapper(); !replayManager) {
        lastEvent_ = "error: replay manager unavailable";
    } else {
        lastEvent_ = "load_requested";
        holdPending_ = hold;
        replayManager.PlayReplayFile(path);
    }
    cvarManager->log(std::string(kLoadCommand) + ": " + lastEvent_ + " (" + path + ")");
    WriteStatus();
}

void ReplayLoader::Release()
{
    holdPending_ = false;
    auto viewer = Viewer();
    if (!gameWrapper->IsInReplay() || !viewer) {
        lastEvent_ = "error: not in replay";
    } else {
        viewer.SetPausedForScrub(0);
        lastEvent_ = "released";
    }
    cvarManager->log(std::string(kReleaseCommand) + ": " + lastEvent_);
    WriteStatus();
}

// The replay viewer only exists once the replay has loaded, so the hold is
// retried every tick until it can be applied.
void ReplayLoader::ApplyPendingHold()
{
    if (!holdPending_ || !gameWrapper->IsInReplay()) return;
    auto viewer = Viewer();
    if (!viewer) return;
    viewer.SetPausedForScrub(1);
    holdPending_ = false;
    lastEvent_ = "held";
    cvarManager->log("replayloader: holding replay on its first frame");
}

void ReplayLoader::OnTick()
{
    ApplyPendingHold();
    const auto now = std::chrono::steady_clock::now();
    if (now - lastStatusWrite_ < kStatusInterval) return;
    lastStatusWrite_ = now;
    WriteStatus();
}

void ReplayLoader::WriteStatus()
{
    const bool inReplay = gameWrapper->IsInReplay();
    int frame = -1;
    int numFrames = -1;
    bool paused = false;
    if (inReplay) {
        if (auto server = gameWrapper->GetGameEventAsReplay()) {
            frame = server.GetCurrentReplayFrame();
            if (auto replay = server.GetReplay()) numFrames = replay.GetNumFrames();
        }
        if (auto viewer = Viewer()) paused = viewer.GetbPausedForScrub() != 0;
    }

    std::ostringstream json;
    json << "{\"time\": " << std::fixed << UnixTimeSeconds()
         << ", \"load_count\": " << loadCount_
         << ", \"last_event\": \"" << JsonEscape(lastEvent_) << "\""
         << ", \"requested_file\": \"" << JsonEscape(requestedFile_) << "\""
         << ", \"in_replay\": " << (inReplay ? "true" : "false")
         << ", \"paused\": " << (paused ? "true" : "false")
         << ", \"frame\": " << frame
         << ", \"num_frames\": " << numFrames << "}";

    // Write then rename, so readers never see a half-written file.
    const auto statusPath = gameWrapper->GetDataFolder() / kStatusFileName;
    auto tempPath = statusPath;
    tempPath += ".tmp";
    {
        std::ofstream out(tempPath, std::ios::trunc);
        if (!out) return;
        out << json.str();
    }
    std::error_code ec;
    std::filesystem::rename(tempPath, statusPath, ec);
}
