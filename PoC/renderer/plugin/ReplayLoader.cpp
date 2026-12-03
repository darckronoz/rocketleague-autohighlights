// ReplayLoader: BakkesMod plugin that loads a .replay file on request.
//
// Command (must be whitelisted in bakkesmod/data/rcon_commands.cfg to use over rcon):
//   ah_load_replay "<absolute path to .replay>"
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
    void Load(const std::string& path);
    void OnTick();
    void WriteStatus();

    int loadCount_ = 0;
    std::string lastEvent_ = "idle";
    std::string requestedFile_;
    std::chrono::steady_clock::time_point lastStatusWrite_{};
};

BAKKESMOD_PLUGIN(ReplayLoader, "Replay loader for rocketleague-autohighlights", "0.1", PLUGINTYPE_REPLAY)

void ReplayLoader::onLoad()
{
    cvarManager->registerNotifier(kLoadCommand, [this](std::vector<std::string> args) {
        const std::string path = args.size() > 1 ? args[1] : "";
        // rcon commands may arrive off the game thread; game state is only touched on it.
        gameWrapper->Execute([this, path](GameWrapper*) { Load(path); });
    }, "Load and play a replay file: ah_load_replay \"<absolute path>\"", PERMISSION_ALL);

    // A hooked event instead of a self-rescheduling SetTimeout, so unloading the plugin is clean.
    gameWrapper->HookEvent(kTickEvent, [this](std::string) { OnTick(); });
}

void ReplayLoader::onUnload()
{
    gameWrapper->UnhookEvent(kTickEvent);
}

void ReplayLoader::Load(const std::string& path)
{
    ++loadCount_;
    requestedFile_ = path;
    std::error_code ec;
    if (path.empty()) {
        lastEvent_ = "error: missing path";
    } else if (!std::filesystem::is_regular_file(path, ec)) {
        lastEvent_ = "error: file not found";
    } else if (auto replayManager = gameWrapper->GetReplayManagerWrapper(); !replayManager) {
        lastEvent_ = "error: replay manager unavailable";
    } else {
        lastEvent_ = "load_requested";
        replayManager.PlayReplayFile(path);
    }
    cvarManager->log(std::string(kLoadCommand) + ": " + lastEvent_ + " (" + path + ")");
    WriteStatus();
}

void ReplayLoader::OnTick()
{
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
    if (inReplay) {
        if (auto server = gameWrapper->GetGameEventAsReplay()) {
            frame = server.GetCurrentReplayFrame();
            if (auto replay = server.GetReplay()) numFrames = replay.GetNumFrames();
        }
    }

    std::ostringstream json;
    json << "{\"time\": " << std::fixed << UnixTimeSeconds()
         << ", \"load_count\": " << loadCount_
         << ", \"last_event\": \"" << JsonEscape(lastEvent_) << "\""
         << ", \"requested_file\": \"" << JsonEscape(requestedFile_) << "\""
         << ", \"in_replay\": " << (inReplay ? "true" : "false")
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
